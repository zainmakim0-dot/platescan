import sqlite3

import httpx

from platescan.alerts import AlertService, MacNotifier, WebhookNotifier, fuzzy_matches, pattern_matches, valid_webhook
from platescan.bus import Bus
from platescan.store import DEFAULT_SETTINGS, Store


def test_pattern_matches_wildcards_and_cleaning():
    assert pattern_matches("AXJL*", "AXJL595")
    assert pattern_matches("axjl-5?5", "AXJL595")
    assert pattern_matches("*595", "AXJL595")
    assert not pattern_matches("AXJL5", "AXJL595")
    assert not pattern_matches("BXJL*", "AXJL595")


def test_fuzzy_matches_one_lookalike_or_unsure_char():
    assert fuzzy_matches("AXJL555", "AXJL5S5")                      # S looks like 5
    assert fuzzy_matches("AXJL595", "AXJL545", (0.99,) * 5 + (0.6, 0.99))  # unsure char
    assert not fuzzy_matches("AXJL595", "AXJL545", (0.99,) * 7)     # sure and not a lookalike
    assert not fuzzy_matches("AXJL595", "AXJL5S6")                   # two differences
    assert not fuzzy_matches("AXJL*", "AXJL5S5")                     # wildcards: exact rules only


class FakeNotifier:
    def __init__(self, on=True):
        self.on, self.sent = on, []
    def enabled(self):
        return self.on
    def send(self, title, body, payload):
        self.sent.append((title, body, payload))


def setup(tmp_path, **settings):
    st = Store(tmp_path / "a.db")
    s = dict(DEFAULT_SETTINGS, **settings)
    bus = Bus()
    published = []
    bus.publish = lambda kind, data: published.append((kind, data))
    n = FakeNotifier()
    svc = AlertService(st, bus, [n, FakeNotifier(on=False)], lambda: s)
    return st, svc, n, published


def event(st, plate="AXJL595", record_id=None):
    i = st.add_event(plate=plate, display=plate, source="camera", first_seen=1000.0, record_id=record_id)
    return st.get_event(i)


def test_check_creates_one_alert_per_event_and_watch(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    w = st.add_watch("AXJL*", "Stolen")
    e = event(st)
    got = svc.check(e)
    assert [a["reason"] for a in got] == ["watchlist"] and got[0]["label"] == "Stolen"
    assert svc.check(e) == []                                  # same event again: no duplicate
    assert len(st.list_alerts()) == 1 and len(n.sent) == 1
    assert "AXJL595" in n.sent[0][0] + n.sent[0][1] and n.sent[0][2]["watch_id"] == w
    assert pub[0][0] == "alert" and pub[0][1]["event"]["plate"] == "AXJL595"


def test_inactive_and_fuzzy_rules(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    w1 = st.add_watch("AXJL555", "exact", fuzzy=True)
    st.add_watch("AXJL5S5", "off")
    st.update_watch(st.list_watch()[0]["id"], active=False)   # newest first: the "off" rule
    e = event(st, "AXJL5S5")
    got = svc.check(e, chars=(0.99,) * 7)
    assert [(a["watch_id"], a["reason"]) for a in got] == [(w1, "watchlist-possible")]


def test_candidate_reading_matches(tmp_path):
    st, svc, n, pub = setup(tmp_path)
    st.add_watch("AXJL595", "cand", fuzzy=False)
    got = svc.check(event(st, "AXJL555"), candidates=["AXJL595"])
    assert got and got[0]["reason"] == "watchlist-possible"


def test_unlisted_rule(tmp_path):
    st, svc, n, pub = setup(tmp_path, alert_unlisted=True)
    assert [a["reason"] for a in svc.check(event(st, "ZZZZ999"))] == ["unlisted"]
    assert svc.check(event(st, "AXJL595", record_id="00440")) == []


def test_event_publishes_and_webhook_all(tmp_path):
    st, svc, n, pub = setup(tmp_path, webhook_events="all")
    sent = []
    svc.webhook = type("W", (), {"enabled": lambda self: True, "send": lambda self, t, b, p: sent.append(p)})()
    e = event(st)
    svc.event(e, "new")
    assert pub[-1][0] == "event.new" and sent and sent[0]["event"]["plate"] == "AXJL595"


def test_valid_webhook():
    assert valid_webhook("https://hooks.example.com/x") and valid_webhook("http://192.168.1.5:8123/api/webhook/p")
    assert not valid_webhook("file:///etc/passwd") and not valid_webhook("") and not valid_webhook("javascript:x")


def test_webhook_notifier_posts_json():
    seen = {}
    def handler(req):
        seen["url"] = str(req.url)
        seen["json"] = req.read().decode()
        return httpx.Response(200)
    s = dict(DEFAULT_SETTINGS, webhook_url="https://hooks.example.com/p")
    w = WebhookNotifier(lambda: s, client=httpx.Client(transport=httpx.MockTransport(handler)))
    ok, detail = w.send_sync("Watchlist: AXJL-595", "Stolen", {"plate": "AXJL595"})
    assert ok and seen["url"] == "https://hooks.example.com/p" and '"plate": "AXJL595"' in seen["json"]


def test_mac_notifier_command(monkeypatch):
    calls = []
    monkeypatch.setattr("platescan.alerts.subprocess.Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setattr("platescan.alerts.sys.platform", "darwin")
    s = dict(DEFAULT_SETTINGS, notify_macos=True)
    m = MacNotifier(lambda: s)
    assert m.enabled()
    m.send('Plate "AXJL-595"', "Stolen \\ car", {})
    assert calls[0][0] == "osascript" and 'display notification' in calls[0][2]
    assert '\\"AXJL-595\\"' in calls[0][2]
    m.send("Alert", "Stolen car\nnewline\r\nand more", {})    # a label with embedded newlines
    assert "\n" not in calls[1][2] and "\r" not in calls[1][2]
    assert 'display notification' in calls[1][2]


class FlakyAddAlert:
    """Wraps a Store; the first add_alert call raises, every call after (and every other
    method, via delegation) behaves normally."""
    def __init__(self, store):
        self._store = store
        self.armed = True

    def add_alert(self, *args, **kwargs):
        if self.armed:
            self.armed = False
            raise sqlite3.OperationalError("database is locked")
        return self._store.add_alert(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._store, name)


class BrokenListWatch:
    """Wraps a Store whose list_watch() always raises; everything else delegates."""
    def __init__(self, store):
        self._store = store

    def list_watch(self):
        raise sqlite3.OperationalError("disk I/O error")

    def __getattr__(self, name):
        return getattr(self._store, name)


def test_check_recovers_after_a_failed_insert(tmp_path):
    st = Store(tmp_path / "a.db")
    st.add_watch("AXJL*", "Stolen")
    flaky = FlakyAddAlert(st)
    svc = AlertService(flaky, Bus(), [], lambda: dict(DEFAULT_SETTINGS))
    e = event(st)
    assert svc.check(e) == []                     # the insert raised; check() swallows it
    assert st.list_alerts() == []                  # nothing was persisted, nothing to dedupe on
    got = svc.check(e)                             # retried on the same event: not suppressed
    assert [a["reason"] for a in got] == ["watchlist"]
    assert len(st.list_alerts()) == 1


def test_check_swallows_rule_evaluation_errors(tmp_path):
    st = Store(tmp_path / "a.db")
    broken = BrokenListWatch(st)
    svc = AlertService(broken, Bus(), [], lambda: dict(DEFAULT_SETTINGS))
    assert svc.check(event(st)) == []              # list_watch() raised; check() must not raise


def test_event_never_raises_when_settings_fail(tmp_path):
    st = Store(tmp_path / "a.db")
    def boom():
        raise RuntimeError("settings store unavailable")
    svc = AlertService(st, Bus(), [], boom)
    svc.event(event(st), "new")                    # must not raise


def test_dedupe_survives_a_new_alert_service_instance(tmp_path):
    st = Store(tmp_path / "a.db")
    st.add_watch("AXJL*", "Stolen")
    bus = Bus()
    e = event(st)
    got1 = AlertService(st, bus, [], lambda: dict(DEFAULT_SETTINGS)).check(e)
    assert [a["reason"] for a in got1] == ["watchlist"]
    got2 = AlertService(st, bus, [], lambda: dict(DEFAULT_SETTINGS)).check(e)   # a fresh instance
    assert got2 == []                              # does not re-alert; the store remembers
    assert len(st.list_alerts()) == 1
