"""The webhook outbox: queued in the database, retried with backoff, bounded, never the network."""
import json

import httpx

from platescan.alerts import AlertService, WebhookNotifier
from platescan.outbox import WebhookOutbox, backoff, fingerprint
from platescan.store import DEFAULT_SETTINGS, SCHEMA_VERSION, Store


class Clock:
    def __init__(self, t=1000.0):
        self.t = t
    def __call__(self):
        return self.t


class Sender:
    def __init__(self, answers=()):
        self.answers, self.bodies = list(answers), []
    def __call__(self, body, url=""):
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
    def boom(body, url):
        raise RuntimeError("bug")
    ob = outbox(tmp_path, boom, clock)
    ob.enqueue("t", "b", {})
    ob.run_once()
    assert ob.status()["pending"] == 1 and ob.status()["last_error"] == "Delivery failed (RuntimeError)."


def test_the_worker_delivers_in_the_background(tmp_path):
    import threading
    got = threading.Event()
    def send(body, url):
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


# -- deletion and retention reach the outbox ------------------------------------------------

def _queue_event(st, ob, plate="AXJL595", t=1000.0):
    ev = st.add_event(plate=plate, display=plate, source="camera", first_seen=t, last_seen=t)
    ob.enqueue(f"Plate new: {plate}", "camera", {"event": st.get_event(ev), "kind": "new"})
    return ev


def _bodies(st):
    return [json.loads(r[0]) for r in st._q("SELECT body FROM outbox ORDER BY id")]


def test_deleting_reads_deletes_their_queued_webhooks(tmp_path):
    ob = outbox(tmp_path, Sender([(False, "x")] * 50), Clock())
    st = ob.store
    a, b, c = _queue_event(st, ob, "AAA111"), _queue_event(st, ob, "BBB222"), _queue_event(st, ob, "CCC333", t=5000.0)
    held = _queue_event(st, ob, "AAA111")
    st.set_hold(held, True)
    ob.enqueue("Camera offline", "Gate", {"camera": 1})          # no event: stays
    assert st.delete_event(b)
    assert [x["event"]["plate"] for x in _bodies(st) if "event" in x] == ["AAA111", "CCC333", "AAA111"]
    assert st.delete_plate("AAA111") == (1, 1)
    assert [x["event"]["id"] for x in _bodies(st) if "event" in x] == [c, held]   # the held read stays
    assert st.prune(before=2000.0) == 0 and st.prune(before=6000.0) == 1
    assert [x["event"]["id"] for x in _bodies(st) if "event" in x] == [held]
    assert any(x["title"] == "Camera offline" for x in _bodies(st))
    assert a not in [x.get("event", {}).get("id") for x in _bodies(st)]


def test_the_storage_cap_and_delete_all_reach_the_outbox(tmp_path):
    ob = outbox(tmp_path, Sender(), Clock())
    st = ob.store
    ev = _queue_event(st, ob)
    assert st.delete_oldest_unheld(1)[0] == 1
    assert _bodies(st) == []
    _queue_event(st, ob)
    ob.enqueue("Camera offline", "Gate", {"camera": 1})
    st.delete_all()
    assert _bodies(st) == [] and ev


def test_dead_rows_live_no_longer_than_retention(tmp_path):
    clock = Clock()
    days = {"v": 2}
    ob = WebhookOutbox(Store(tmp_path / "o.db"), Sender([(False, "x")] * 50), clock, give_up=0,
                       keep_dead=lambda: days["v"] * 86400.0)
    ob.enqueue("t", "b", {"plate": "AXJL595"})
    ob.run_once()
    assert ob.status()["dead"] == 1
    clock.t += 1.5 * 86400
    ob.run_once()
    assert ob.status()["dead"] == 1
    clock.t += 1 * 86400                                       # past 2 days (less than the week)
    ob.run_once()
    assert ob.status()["dead"] == 0


def test_alert_service_keeps_dead_rows_for_the_lesser_of_a_week_and_retention():
    from platescan.outbox import KEEP_DEAD_S
    svc = AlertService.__new__(AlertService)
    for days, want in ((30, KEEP_DEAD_S), (3, 3 * 86400), (0, KEEP_DEAD_S)):
        svc.settings = lambda d=days: {"retention_days": d}
        assert svc._keep_dead() == want


def test_a_new_webhook_address_clears_the_backlog(tmp_path):
    from platescan.services import Paths, Services
    from tests.test_api import R
    s = Services(Paths(tmp_path), photo_reader=R(), frame_reader_factory=R, vehicles=None, notifiers=[],
                 start_threads=False)
    try:
        s.update_settings({"webhook_url": "https://old.example/hook"})
        s.alerts.outbox.enqueue("Plate alert", "x", {"event": {"id": 1, "plate": "AXJL595"}})
        s.store.outbox_add("{}", 1.0, 10)
        s.store._x("UPDATE outbox SET status='dead' WHERE id=(SELECT MAX(id) FROM outbox)")
        s.update_settings({"retention_days": 10})                 # unrelated change: kept
        assert s.store.outbox_status()["pending"] == 1 and s.store.outbox_status()["dead"] == 1
        s.update_settings({"webhook_url": "https://new.example/hook"})
        assert s.store._q("SELECT COUNT(*) FROM outbox")[0][0] == 0
    finally:
        s.stop()


def test_a_v4_outbox_gets_event_columns_from_its_bodies(tmp_path):
    import sqlite3
    path = tmp_path / "v4.db"
    Store(path).close()
    db = sqlite3.connect(str(path), isolation_level=None)
    db.execute("DROP INDEX ob_event")
    db.execute("ALTER TABLE outbox DROP COLUMN event_id")
    db.execute("ALTER TABLE outbox DROP COLUMN plate")
    db.execute("ALTER TABLE outbox DROP COLUMN dest")
    db.execute("INSERT INTO settings (key, value) VALUES ('webhook_url', ?)", (json.dumps("https://hooks.example/x"),))
    db.execute("INSERT INTO outbox (created_at, next_at, body) VALUES (1, 1, ?)",
               (json.dumps({"title": "t", "event": {"id": 7, "plate": "AXJL595"}}),))
    db.execute("INSERT INTO outbox (created_at, next_at, body) VALUES (1, 1, ?)", (json.dumps({"title": "beat"}),))
    db.execute("PRAGMA user_version=4")
    db.close()
    for _ in range(2):                                         # idempotent
        st = Store(path)
        assert st._q("PRAGMA user_version")[0][0] == SCHEMA_VERSION == 7
        assert [tuple(r) for r in st._q("SELECT event_id, plate FROM outbox ORDER BY id")] == \
            [(7, "AXJL595"), (None, None)]
        # queued before v5 for the address set then: still that address's
        assert {r[0] for r in st._q("SELECT dest FROM outbox")} == {fingerprint("https://hooks.example/x")}
        st.close()


def test_rows_never_reach_an_address_set_after_they_were_fetched(tmp_path, monkeypatch):
    """The address changes after the worker fetched its rows but before it posts them (and
    the change's clear runs too late): nothing queued for the old address reaches the new one."""
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, webhook_url="https://old.example/hook", webhook_events="all")
    svc = AlertService(st, None, [], lambda: s)
    posted = []
    svc.webhook._client = httpx.Client(transport=httpx.MockTransport(
        lambda r: posted.append(str(r.url)) or httpx.Response(200)))
    for plate in ("AAA111", "BBB222"):
        ev = st.get_event(st.add_event(plate=plate, display=plate, source="upload", first_seen=1.0, last_seen=1.0))
        svc.event(ev, "new")
    real_due = st.outbox_due

    def due_then_change(now, limit=50):
        rows = real_due(now, limit)
        s["webhook_url"] = "https://new.example/hook"            # changed mid-pass, before delivery
        return rows
    monkeypatch.setattr(st, "outbox_due", due_then_change)
    svc.outbox.run_once()
    assert posted == [] and st._q("SELECT COUNT(*) FROM outbox")[0][0] == 0
    monkeypatch.setattr(st, "outbox_due", real_due)
    ev = st.get_event(st.add_event(plate="CCC333", display="CCC333", source="upload", first_seen=2.0, last_seen=2.0))
    svc.event(ev, "new")                                         # queued for the new address: goes there
    svc.outbox.run_once()
    assert posted == ["https://new.example/hook"]


def test_a_row_queued_just_before_the_address_changes_is_not_sent_to_the_new_one(tmp_path):
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, webhook_url="https://old.example/hook")
    svc = AlertService(st, None, [], lambda: s)
    posted = []
    svc.webhook._client = httpx.Client(transport=httpx.MockTransport(
        lambda r: posted.append(str(r.url)) or httpx.Response(200)))
    svc.outbox.enqueue("Plate alert", "x", {"event": {"id": 1, "plate": "AXJL595"}})
    s["webhook_url"] = "https://new.example/hook"                # no clear ran at all
    svc.outbox.run_once()
    assert posted == [] and svc.outbox.status()["pending"] == 0


# -- where a webhook may point ------------------------------------------------------------

def test_webhook_addresses_follow_the_camera_host_rules():
    from platescan.alerts import valid_webhook
    for ok in ("https://hooks.example/x", "http://127.0.0.1:8123/api/webhook/x", "http://192.168.1.20/hook",
               "http://[::1]:9000/h", "http://homeassistant.local/x"):
        assert valid_webhook(ok), ok
    for bad in ("http://169.254.169.254/latest/meta-data", "http://0.0.0.0/x", "http://[fe80::1]/x",
                "http://224.0.0.1/x", "http://2852039166/x", "http://0xA9FEA9FE/x", "ftp://hooks.example/x",
                "http://[::ffff:169.254.169.254]/x"):
        assert not valid_webhook(bad), bad


def test_a_webhook_name_resolving_to_link_local_is_refused_and_never_posted(tmp_path, monkeypatch):
    import socket

    import pytest

    from platescan.services import validate_settings
    monkeypatch.setattr("platescan.camhosts.getaddrinfo",
                        lambda host, *a, **kw: [(socket.AF_INET, 0, 0, "", ("169.254.169.254", 0))]
                        if host == "metadata.evil" else [(socket.AF_INET, 0, 0, "", ("10.0.0.5", 0))])
    with pytest.raises(ValueError, match="isn't allowed"):
        validate_settings({"webhook_url": "http://metadata.evil/latest"})
    with pytest.raises(ValueError):
        validate_settings({"webhook_url": "http://169.254.169.254/latest"})
    assert validate_settings({"webhook_url": "http://alarm.lan/hook"})          # LAN: fine
    # stored anyway (by the CLI, or the name changed what it resolves to): never posted
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, webhook_url="http://metadata.evil/latest")
    w = WebhookNotifier(lambda: s)
    calls = []
    w._client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)))
    assert w.deliver("{}") == (False, "This webhook address isn't allowed.") and calls == []
    s["webhook_url"] = "http://alarm.lan/hook"
    assert w.deliver("{}")[0] is True and len(calls) == 1
    st.close()


def test_every_send_checks_the_host_right_before_it(tmp_path, monkeypatch):
    """Saved while the name didn't resolve (allowed), it later resolves to the metadata
    service: outbox rows, heartbeats and the notify test are all refused, nothing is posted."""
    import socket

    from platescan.health import CameraHealth
    answers = {"hooks.later": None}

    def lookup(host, *a, **kw):
        ip = answers.get(host)
        if ip is None:
            raise socket.gaierror(socket.EAI_NONAME, "no")
        return [(socket.AF_INET, 0, 0, "", (ip, 0))]
    monkeypatch.setattr("platescan.camhosts.getaddrinfo", lookup)
    from platescan.services import validate_settings
    assert validate_settings({"webhook_url": "http://hooks.later/x"})          # unresolved: allowed to save
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, webhook_url="http://hooks.later/x", heartbeat_minutes=1)
    svc = AlertService(st, None, [], lambda: s)
    calls = []
    svc.webhook._client = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)))
    answers["hooks.later"] = "169.254.169.254"
    svc.outbox.enqueue("Plate alert", "x", {"event": {"id": 1, "plate": "AXJL595"}})
    svc.outbox.run_once()
    assert calls == [] and svc.outbox.status()["last_error"] == "This webhook address isn't allowed."
    assert svc.webhook.test_sync("t", "b", {}) == (False, "This webhook address isn't allowed.")
    hb = CameraHealth(None, svc, lambda: s)
    assert hb.heartbeat(10_000.0, states=[]) is True
    svc.outbox.run_once()
    assert calls == []
    answers["hooks.later"] = "10.0.0.7"                                         # a LAN address: sent
    assert svc.webhook.test_sync("t", "b", {})[0] is True and len(calls) == 1
    st.close()


def test_a_redirect_is_a_failure_and_never_followed(tmp_path):
    s = dict(DEFAULT_SETTINGS, webhook_url="https://hooks.example/x")
    w = WebhookNotifier(lambda: s)
    calls = []
    w._client = httpx.Client(transport=httpx.MockTransport(
        lambda r: calls.append(str(r.url)) or httpx.Response(302, headers={"Location": "http://169.254.169.254/"})),
        follow_redirects=True)                                   # even a client set to follow
    assert w.deliver("{}") == (False, "The webhook answered with a redirect.")
    assert calls == ["https://hooks.example/x"]
    assert WebhookNotifier(lambda: s)._client.follow_redirects is False
