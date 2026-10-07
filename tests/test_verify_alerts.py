"""Verify before acting: every alert says it is an unverified machine read, and answering one
records what the person found."""
import json

from platescan.alerts import NOTICE, UNLISTED_LABEL

from .test_alerts import event, setup
from .test_api import app_svc, jpg  # noqa: F401  (fixture)


def test_every_alert_channel_carries_the_notice(tmp_path):
    st, svc, n, pub = setup(tmp_path, webhook_url="https://hooks.example.com/t")
    st.add_watch("AXJL*", "Stolen")
    got = svc.check(event(st))
    assert NOTICE == "Unverified machine read — compare the photo with the plate before acting."
    assert got[0]["notice"] == NOTICE and got[0]["verified"] is False                 # API payload
    assert pub[0][1]["notice"] == NOTICE and pub[0][1]["verified"] is False           # SSE
    title, body, payload = n.sent[0]                                                  # macOS notifier
    assert NOTICE in body and "Stolen" in body
    hook = json.loads(st._q("SELECT body FROM outbox")[0][0])                        # webhook
    assert hook["verified"] is False and hook["notice"] == NOTICE and NOTICE in hook["body"]
    row = st.list_alerts()[0]
    assert row["notice"] == NOTICE and row["verified"] is False


def test_unlisted_label_matches_the_app(tmp_path):
    st, svc, n, pub = setup(tmp_path, alert_unlisted=True)
    got = svc.check(event(st, "ZZZZ999"))
    assert got[0]["label"] == UNLISTED_LABEL == "Unlisted plate"
    assert n.sent[0][1].startswith("Unlisted plate.") and pub[0][1]["label"] == "Unlisted plate"


def test_ack_requires_an_outcome_and_records_it(app_svc):  # noqa: F811
    c, s = app_svc
    s.store.add_watch("AXJL*", "Stolen")
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    alert = c.get("/api/alerts").json()[0]
    assert alert["notice"] == NOTICE and alert["outcome"] is None
    for body in ({"id": alert["id"]}, {"id": alert["id"], "outcome": "yes"}, {}):
        r = c.post("/api/alerts/ack", json=body)
        assert r.status_code == 400 and "outcome" in r.json()["detail"]
    r = c.post("/api/alerts/ack", json={"id": alert["id"], "outcome": "misread"})
    assert r.json() == {"acked": 1, "outcome": "misread"}
    row = c.get("/api/alerts").json()[0]
    assert row["acked"] is True and row["outcome"] == "misread" and row["acked_by"] == "admin"
    assert row["acked_at"] > 0 and row["verified"] is False
    c.post("/api/alerts/ack", json={"id": alert["id"], "outcome": "confirmed"})
    assert c.get("/api/alerts").json()[0]["verified"] is True
    audit = s.store.audit_rows(limit=5, action="alert_ack")[0][0]
    assert json.loads(audit["detail"])["outcome"] == "confirmed"


def test_all_open_alerts_can_only_be_dismissed_at_once(app_svc):  # noqa: F811
    c, s = app_svc
    s.store.add_watch("AXJL*", "Stolen")
    c.post("/api/scan?save=true", files={"image": ("a.jpg", jpg(), "image/jpeg")})
    for outcome in ("confirmed", "misread"):
        r = c.post("/api/alerts/ack", json={"outcome": outcome, "ids": [1]})
        assert r.status_code == 400 and "Only dismiss alerts all at once" in r.json()["detail"]
    [al] = c.get("/api/alerts?open=true").json()
    assert al["outcome"] is None
    assert c.post("/api/alerts/ack", json={"outcome": "dismissed", "ids": [al["id"]]}).json() == {
        "acked": 1, "outcome": "dismissed", "ids": [al["id"]]}
