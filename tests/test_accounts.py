"""Accounts, sessions, roles and the audit log (spec 2026-10-03 §1 and §2)."""
import csv
import io
import json

import pytest
from fastapi.testclient import TestClient

from platescan import accounts, audit
from platescan.accounts import COOKIE, IDLE_TIMEOUT, SESSION_LIFE, LoginThrottle, hash_password, verify_password
from platescan.server import create_app
from platescan.services import Paths, Services

from .conftest import PASSWORD, make_user, signed_in

LOCAL = ("127.0.0.1", 5000)
LOCAL_URL = "http://127.0.0.1:8765"
REMOTE = ("192.168.1.50", 5000)


@pytest.fixture
def svc(tmp_path):
    s = Services(Paths(tmp_path), photo_reader=None, frame_reader_factory=None, vehicles=None, notifiers=[],
                 start_threads=False)
    yield s
    s.stop()


@pytest.fixture
def app(svc):
    return create_app(svc)


def here(app, **kw) -> TestClient:
    """A browser tab on this Mac, not signed in."""
    return TestClient(app, client=LOCAL, base_url=LOCAL_URL, **kw)


def login(client, username="admin", password=PASSWORD, purpose="Parking enforcement", **form):
    return client.post("/login", data={"username": username, "password": password, "purpose": purpose, **form},
                       follow_redirects=False)


def rows(svc, action=None):
    return svc.store.audit_rows(limit=1000, action=action)[0]


# -- passwords --------------------------------------------------------------------------------

def test_password_hash_format_and_verify():
    h = hash_password("a long enough password")
    scheme, n, r, p, salt, digest = h.split("$")
    assert (scheme, n, r, p) == ("scrypt", str(2 ** 14), "8", "1")
    assert verify_password("a long enough password", h)
    assert not verify_password("a long enough passworD", h) and not verify_password("", h)
    assert hash_password("a long enough password") != h                    # a new salt every time
    for bad in (None, "", "plain", "scrypt$1$8$1$x$y", "bcrypt$16384$8$1$AAAA$AAAA", h.replace("scrypt", "sha1"),
                "scrypt$99999999$8$1$" + h.split("$", 4)[4], h[:-4] + "!!!!"):
        assert not verify_password("a long enough password", bad)          # never raises, never passes


def test_password_and_username_rules(svc):
    with pytest.raises(ValueError, match="at least 12 characters"):
        svc.accounts.add_user("sam", "short", "viewer")
    for bad in ("", " ", "-sam", "sam smith", "a" * 65, "sam/../x", None):
        with pytest.raises(ValueError, match="username"):
            svc.accounts.add_user(bad, PASSWORD, "viewer")
    with pytest.raises(ValueError, match="role"):
        svc.accounts.add_user("sam", PASSWORD, "root")
    svc.accounts.add_user("Sam.Smith@site", PASSWORD, "viewer")
    with pytest.raises(ValueError, match="taken"):
        svc.accounts.add_user("sam.smith@SITE", PASSWORD, "viewer")       # names are case-insensitive


# -- setup --------------------------------------------------------------------------------------

def test_setup_mode_sends_everything_to_setup_on_this_mac_only(app, svc):
    c = here(app)
    assert c.get("/", follow_redirects=False).headers["location"] == "/setup"
    assert c.get("/login", follow_redirects=False).headers["location"] == "/setup"
    r = c.get("/api/events")
    assert r.status_code == 503 and "/setup on the Mac running it" in r.json()["detail"]
    assert c.get("/api/health").status_code == 200 and c.get("/privacy", follow_redirects=False).status_code != 503
    remote = TestClient(app, client=LOCAL, base_url=LOCAL_URL, headers={"X-Forwarded-For": "203.0.113.9"})
    page = remote.get("/plates")
    assert page.status_code == 503 and "Finish setup on the Mac" in page.text
    assert remote.get("/api/events").status_code == 503 and remote.get("/setup").status_code == 503


def test_setup_needs_the_terms_matching_passwords_and_a_long_one(app, svc):
    c = here(app)
    page = c.get("/setup").text
    assert "<script" not in page and 'name="terms"' in page
    assert "check every read against the photo" in page and "privacy policy" in page
    assert 'name="purpose"' in page and "Access control" in page            # the sign-in's reason control
    base = {"username": "boss", "password": PASSWORD, "confirm": PASSWORD, "purpose": "Access control"}
    r = c.post("/setup", data=base)
    assert r.status_code == 400 and "Accept the terms" in r.text
    r = c.post("/setup", data={**base, "confirm": PASSWORD + "x", "terms": "yes"})
    assert r.status_code == 400 and "not the same" in r.text
    r = c.post("/setup", data={**base, "password": "short", "confirm": "short", "terms": "yes"})
    assert r.status_code == 400 and "12 characters" in r.text
    r = c.post("/setup", data={**base, "purpose": "", "terms": "yes"})
    assert r.status_code == 400 and "reason" in r.text.lower()
    r = c.post("/setup", data={**base, "purpose": "Other", "terms": "yes"})
    assert r.status_code == 400                                              # Other, without saying why
    assert svc.accounts.needs_setup()
    ok = c.post("/setup", data={**base, "terms": "yes"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/" and COOKIE in ok.cookies
    assert not svc.accounts.needs_setup() and svc.store.get_user(username="boss")["role"] == "admin"
    assert c.get("/api/me").json()["role"] == "admin"                       # signed in by setup
    assert c.get("/api/me").json()["purpose"] == "Access control"           # with a reason, like a sign-in
    assert c.get("/setup", follow_redirects=False).headers["location"] == "/login"   # once only
    again = here(app).post("/setup", data={**base, "username": "other", "terms": "yes"}, follow_redirects=False)
    assert again.headers["location"] == "/login" and svc.store.user_count() == 1
    [row] = rows(svc, "setup")
    assert row["username"] == "boss" and json.loads(row["detail"])["terms_accepted"]


# -- sign-in ------------------------------------------------------------------------------------

def test_sign_in_with_a_reason_for_access(app, svc):
    make_user(svc, "admin")
    c = here(app)
    page = c.get("/login").text
    for choice in ("Parking enforcement", "Access control", "Security incident investigation", "Other"):
        assert f">{choice}</option>" in page
    r = login(c, purpose="")
    assert r.status_code == 400 and "reason for access" in r.text and COOKIE not in r.cookies
    r = login(c, purpose="Other")
    assert r.status_code == 400 and "say why" in r.text
    assert login(c, purpose="Made up").status_code == 400
    ok = login(c, purpose="Other", purpose_other="  Insurance   claim 4411 ")
    assert ok.status_code == 303 and ok.headers["location"] == "/"
    me = c.get("/api/me").json()
    assert me["purpose"] == "Insurance claim 4411" and me["username"] == "admin" and me["role"] == "admin"
    assert me["purposes"][0] == "Parking enforcement" and me["require_purpose"] is True
    [row] = rows(svc, "sign_in")
    assert row["purpose"] == "Insurance claim 4411" and row["ip"] == "127.0.0.1"
    svc.update_settings({"require_purpose": False})
    assert login(here(app), purpose="").status_code == 303


def test_failed_sign_in_is_recorded_and_says_nothing_about_which_part_was_wrong(app, svc):
    make_user(svc, "admin")
    unknown = login(here(app), username="nobody")
    wrong = login(here(app), password="wrong password!")
    assert unknown.status_code == wrong.status_code == 401
    assert "don&#x27;t match" in unknown.text and "don&#x27;t match" in wrong.text
    assert [r["username"] for r in rows(svc, "sign_in_failed")] == ["admin", "nobody"]


def test_disabled_users_cannot_sign_in(app, svc):
    make_user(svc, "admin")
    u = make_user(svc, "sam", "viewer")
    svc.accounts.update_user(u["id"], active=False)
    assert login(here(app), username="sam").status_code == 401


def test_username_lockout_and_its_end(app, svc, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(accounts, "clock", lambda: now[0])
    make_user(svc, "admin")
    for i in range(10):                       # from ten addresses: the per-address limit never trips
        c = TestClient(app, client=(f"10.0.0.{i}", 1), base_url=LOCAL_URL)
        assert login(c, password="wrong password!").status_code == 401
    other = TestClient(app, client=("10.0.1.1", 1), base_url=LOCAL_URL)
    r = login(other)
    assert r.status_code == 429 and "15 minutes" in r.text                 # even the right password
    assert login(other, username="ADMIN").status_code == 429               # in any case
    now[0] += accounts.LOCKOUT + 1
    assert login(other).status_code == 303


def test_unknown_usernames_never_reach_the_lockout_table(app, svc):
    make_user(svc, "admin")
    for i in range(30):                       # made-up names, each from its own address
        c = TestClient(app, client=(f"10.0.2.{i}", 1), base_url=LOCAL_URL)
        assert login(c, username=f"nobody{i}", password="wrong password!").status_code == 401
    assert not svc.accounts.throttle._fails and not svc.accounts.throttle._locked
    assert login(TestClient(app, client=("10.0.3.1", 1), base_url=LOCAL_URL)).status_code == 303


def test_an_administrator_set_password_must_be_changed_before_anything_else(app, svc):
    make_user(svc, "admin")
    admin = signed_in(app, "admin", base_url=LOCAL_URL)
    uid = admin.post("/api/users", json={"username": "kim", "password": "temporary-pass-1", "role": "operator"}).json()["id"]
    assert svc.store.get_user(user_id=uid)["must_change"]
    kim = TestClient(app, client=("10.0.4.1", 1), base_url=LOCAL_URL)
    assert login(kim, username="kim", password="temporary-pass-1").status_code == 303
    r = kim.get("/api/events")
    assert r.status_code == 403 and "new password" in r.json()["detail"]
    assert r.headers["X-Platescan-Error"] == "must-change"
    assert kim.get("/api/me").json()["must_change"] is True
    r = kim.post("/api/me/password", json={"current": "temporary-pass-1", "new": "temporary-pass-1"})
    assert r.status_code == 400 and "not the one you have now" in r.json()["detail"]
    assert kim.get("/api/me").json()["must_change"] is True               # still the admin's password
    assert kim.post("/api/me/password", json={"current": "temporary-pass-1", "new": "kims-own-password"}).status_code == 200
    assert kim.get("/api/events").status_code == 200


def test_throttle_groups_ipv6_by_64_and_its_window_moves():
    t = LoginThrottle()
    for i in range(10):
        assert t.allow_address(f"2001:db8:0:1::{i + 1:x}", now=1000.0)    # ten addresses, one /64
    assert not t.allow_address("2001:db8:0:1:ffff::1", now=1000.0)
    assert t.allow_address("2001:db8:0:2::1", now=1000.0)                  # the next /64 is its own
    for _ in range(9):
        assert t.allow_address("192.0.2.7", now=1000.0)
    assert t.allow_address("::ffff:192.0.2.7", now=1000.0)                 # the IPv4-mapped form: same bucket
    assert not t.allow_address("192.0.2.7", now=1000.0)
    assert t.allow_address("192.0.2.7", now=1000.0 + accounts.ADDRESS_WINDOW + 1)


def test_throttle_memory_is_bounded_without_locking_anyone_out():
    t = LoginThrottle(max_tracked=100)
    for i in range(500):
        assert t.allow_address(f"10.0.{i // 256}.{i % 256}", now=1000.0)  # new addresses never wait
        t.failed(f"user{i}", now=1000.0)
    assert len(t._tries) == 100 and len(t._fails) == 100
    for _ in range(10):
        t.failed("target", now=2000.0)
    for i in range(500):                                                   # a flood of other names...
        t.failed(f"flood{i}", now=2000.0)
    assert t.locked("target", now=2001.0)                                  # ...does not unlock an account


# -- sessions ------------------------------------------------------------------------------------

def test_session_absolute_and_idle_expiry(svc):
    u = make_user(svc, "sam", "viewer")
    a = svc.accounts.start_session(u, now=1000.0)
    t = 1000.0
    while t + IDLE_TIMEOUT - 60 < 1000.0 + SESSION_LIFE:                   # active all week...
        t += IDLE_TIMEOUT - 60
        assert svc.accounts.session_user(a, now=t) is not None
    assert svc.accounts.session_user(a, now=1000.0 + SESSION_LIFE) is None  # ...still ends after 7 days
    b = svc.accounts.start_session(u, now=5000.0)
    assert svc.accounts.session_user(b, now=5000.0 + IDLE_TIMEOUT - 1) is not None
    c = svc.accounts.start_session(u, now=5000.0)
    assert svc.accounts.session_user(c, now=5000.0 + IDLE_TIMEOUT + 61) is None   # idle 12 hours
    assert svc.store.get_session(accounts.token_hash(c)) is None                  # and its row is gone
    assert svc.accounts.session_user("made-up-token") is None and svc.accounts.session_user("") is None


def test_only_the_tokens_hash_is_stored(app, svc):
    make_user(svc, "admin")
    c = here(app)
    token = login(c).cookies[COOKIE]
    dump = "\n".join(svc.store._db.iterdump())
    assert token not in dump and accounts.token_hash(token) in dump


def test_sign_out_and_revocation(app, svc):
    make_user(svc, "admin")
    sam = signed_in(app, "viewer", "sam", client=LOCAL, base_url=LOCAL_URL)
    assert sam.get("/api/me").status_code == 200
    r = sam.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert sam.get("/api/me").status_code == 401 and rows(svc, "sign_out")[0]["username"] == "sam"
    sid = svc.store.get_user(username="sam")["id"]
    for change in ({"role": "operator"}, {"active": False}, {"password": "another long password"}):
        c = signed_in(app, "viewer", "sam", client=LOCAL, base_url=LOCAL_URL)
        svc.accounts.update_user(sid, **change)
        assert c.get("/api/me").status_code == 401, change
        svc.accounts.update_user(sid, active=True)


# -- roles ----------------------------------------------------------------------------------------

def test_role_matrix(app, svc):
    anon = here(app)
    viewer = signed_in(app, "viewer", client=LOCAL, base_url=LOCAL_URL)
    operator = signed_in(app, "operator", client=LOCAL, base_url=LOCAL_URL)
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    cases = [  # (method, path, json, least role)
        ("GET", "/api/events", None, "viewer"),
        ("GET", "/api/alerts", None, "viewer"),
        ("GET", "/api/cameras", None, "viewer"),
        ("POST", "/api/watchlist", {"pattern": "AB*"}, "operator"),
        ("POST", "/api/alerts/ack", {"outcome": "dismissed", "ids": [1]}, "operator"),
        ("PATCH", "/api/settings", {"retention_days": 9}, "admin"),
        ("GET", "/api/users", None, "admin"),
        ("GET", "/api/audit", None, "admin"),
        ("GET", "/api/events.csv?reason=check", None, "admin"),
        ("DELETE", "/api/data", None, "admin"),
    ]
    order = ["viewer", "operator", "admin"]
    for method, path, body, least in cases:
        assert anon.request(method, path, json=body).status_code == 401, path
        for role, client in (("viewer", viewer), ("operator", operator), ("admin", admin)):
            r = client.request(method, path, json=body)
            if order.index(role) >= order.index(least):
                assert r.status_code == 200, (role, path, r.text)
            else:
                assert r.status_code == 403, (role, path)
                assert "administrator" in r.json()["detail"], r.json()
    assert operator.post("/api/scan", files={"image": ("a.jpg", b"x", "image/jpeg")}).status_code != 403
    assert viewer.post("/api/scan", files={"image": ("a.jpg", b"x", "image/jpeg")}).status_code == 403
    assert viewer.get("/media/none.jpg").status_code == 404 and anon.get("/media/none.jpg").status_code == 401


def test_only_admins_see_the_webhook_address(app, svc):
    svc.update_settings({"webhook_url": "https://hooks.example/T0KEN"})
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    viewer = signed_in(app, "viewer", client=LOCAL, base_url=LOCAL_URL)
    shown = admin.get("/api/settings").json()["settings"]
    assert shown["webhook_url"] == "https://hooks.example/…" and shown["webhook_set"] is True  # never the token
    seen = viewer.get("/api/settings").json()
    assert "webhook_url" not in seen["settings"] and "webhook_status" not in seen


def test_exports_need_a_reason_and_are_audited(app, svc):
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    for path in ("/api/events.csv", "/api/events.jsonl", "/api/export/corrections.zip", "/api/audit.csv"):
        r = admin.get(path)
        assert r.status_code == 400 and "why you are exporting" in r.json()["detail"], path
        assert admin.get(path, params={"reason": "x" * 201}).status_code == 400
        assert admin.get(path, params={"reason": "Police request 22-118", "q": "AB"}).status_code == 200, path
    got = rows(svc, "export")
    assert {r["target"] for r in got} == {"events.csv", "events.jsonl", "corrections.zip"}
    assert all(json.loads(r["detail"])["reason"] == "Police request 22-118" for r in got)
    assert json.loads(rows(svc, "audit_export")[0]["detail"])["reason"] == "Police request 22-118"


# -- users API ------------------------------------------------------------------------------------

def test_users_api_and_the_last_administrator(app, svc):
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    me = svc.store.get_user(username="admin")
    r = admin.post("/api/users", json={"username": "sam", "password": PASSWORD, "role": "operator"})
    assert r.status_code == 200 and r.json()["role"] == "operator" and r.json()["must_change"] is True
    assert "pw_hash" not in r.json()
    assert admin.post("/api/users", json={"username": "SAM", "password": PASSWORD, "role": "viewer"}).status_code == 409
    assert admin.post("/api/users", json={"username": "kim", "password": "short", "role": "viewer"}).status_code == 400
    assert admin.post("/api/users", json={"username": "kim", "password": PASSWORD, "role": "boss"}).status_code == 400
    assert [u["username"] for u in admin.get("/api/users").json()] == ["admin", "sam"]
    for change in ({"role": "viewer"}, {"active": False}):
        r = admin.patch(f"/api/users/{me['id']}", json=change)
        assert r.status_code == 400 and "at least one active administrator" in r.json()["detail"]
    assert admin.delete(f"/api/users/{me['id']}").status_code == 400
    assert admin.patch(f"/api/users/{me['id']}", json={"active": "no"}).status_code == 400
    sam_id = svc.store.get_user(username="sam")["id"]
    svc.store.update_user(sam_id, must_change=False)                        # sam chose their own password
    sam = signed_in(app, "operator", "sam", client=LOCAL, base_url=LOCAL_URL)
    assert admin.patch(f"/api/users/{sam_id}", json={"role": "admin"}).json()["role"] == "admin"
    assert sam.get("/api/me").status_code == 401                            # role changed: signed out
    assert admin.patch(f"/api/users/{me['id']}", json={"role": "viewer"}).status_code == 200   # sam is admin now
    assert admin.get("/api/me").status_code == 401                          # and so was I
    sam = signed_in(app, "admin", "sam", client=LOCAL, base_url=LOCAL_URL)
    assert sam.delete(f"/api/users/{me['id']}").json() == {"ok": True}
    assert sam.delete(f"/api/users/{me['id']}").status_code == 404
    assert [r["action"] for r in rows(svc) if r["action"].startswith("user_")] == \
        ["user_delete", "user_change", "user_change", "user_add"]


def test_change_own_password_and_purpose(app, svc):
    me = signed_in(app, "viewer", "sam", client=LOCAL, base_url=LOCAL_URL)
    elsewhere = signed_in(app, "viewer", "sam", client=LOCAL, base_url=LOCAL_URL)
    r = me.post("/api/me/password", json={"current": "wrong password!", "new": "brand new password"})
    assert r.status_code == 400 and "current password" in r.json()["detail"]
    assert me.post("/api/me/password", json={"current": PASSWORD, "new": "short"}).status_code == 400
    assert me.post("/api/me/password", json={"current": PASSWORD, "new": "brand new password"}).json() == {"ok": True}
    assert me.get("/api/me").status_code == 200 and elsewhere.get("/api/me").status_code == 401
    assert login(here(app), "sam", "brand new password").status_code == 303
    r = me.post("/api/me/purpose", json={"purpose": "Access control"})
    assert r.status_code == 200 and r.json()["purpose"] == "Access control"
    assert me.get("/api/me").json()["purpose"] == "Access control"
    assert me.post("/api/me/purpose", json={"purpose": ""}).status_code == 400
    [row] = rows(svc, "purpose_change")
    assert json.loads(row["detail"]) == {"from": "Testing", "to": "Access control"}
    assert row["purpose"] == "Access control"


# -- audit ----------------------------------------------------------------------------------------

def test_key_actions_are_audited(app, svc):
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL, purpose="Parking enforcement")
    svc.store.add_event(plate="AB123", display="AB-123", source="photo", first_seen=1000.0)
    eid = svc.store.search()[0][0]["id"]
    admin.get("/api/events")                                               # browsing: logged as "browse"
    admin.get("/api/events", params={"q": "AB1"})
    admin.get("/api/events", params={"q": "AB1"})                          # the same again: debounced
    admin.get("/api/events", params={"q": "AB12"})
    admin.get("/api/plates/AB123")
    admin.get(f"/api/events/{eid}")
    admin.patch(f"/api/events/{eid}", json={"note": "checked"})
    w = admin.post("/api/watchlist", json={"pattern": "AB*", "label": "Stolen"}).json()
    admin.patch(f"/api/watchlist/{w['id']}", json={"active": False})
    admin.delete(f"/api/watchlist/{w['id']}")
    admin.post("/api/alerts/ack", json={"outcome": "dismissed", "ids": [1]})
    admin.patch("/api/settings", json={"webhook_url": "https://hooks.example/S3CRET", "retention_days": 9})
    cam = admin.post("/api/cameras", json={"name": "Gate", "source": "rtsp://u:pw@gate", "enabled": False}).json()
    admin.patch(f"/api/cameras/{cam['id']}", json={"source": "rtsp://u:pw2@gate"})
    admin.delete(f"/api/cameras/{cam['id']}")
    admin.post("/api/list", files={"file": ("p.csv", b"id,plate,special_code\n1,ZZ-999,C\n", "text/csv")})
    admin.post("/api/notify/test")
    admin.delete(f"/api/events/{eid}")
    admin.delete("/api/data")
    got = list(reversed(rows(svc)))
    assert [r["action"] for r in got] == [
        "browse", "search", "search", "plate_view", "event_view", "event_edit", "watchlist_add", "watchlist_change",
        "watchlist_delete", "alert_ack", "settings_change", "camera_add", "camera_edit", "camera_remove",
        "list_import", "webhook_test", "event_delete", "delete_all"]
    assert [r["query"] for r in got[1:3]] == ["AB1", "AB12"]
    assert all(r["username"] == "admin" and r["role"] == "admin" and r["purpose"] == "Parking enforcement"
               for r in got)
    settings_row = got[10]
    assert json.loads(settings_row["detail"]) == {"keys": ["retention_days", "webhook_url"]}
    text = json.dumps([dict(r) for r in got])
    assert "S3CRET" not in text and "pw@gate" not in text and "pw2" not in text   # never a secret


def test_audit_api_filters_and_verify(app, svc):
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    for i in range(5):
        svc.audit.write("search", "sam" if i % 2 else "kim", role="viewer", query=f"AB{i}", now=1000.0 + i)
    d = admin.get("/api/audit", params={"limit": 2}).json()
    assert d["total"] == 5 and [r["query"] for r in d["items"]] == ["AB4", "AB3"]
    assert d["actions"]["search"] == "Searched plates" and d["items"][0]["action_label"] == "Searched plates"
    assert admin.get("/api/audit", params={"user": "SAM"}).json()["total"] == 2
    assert admin.get("/api/audit", params={"since": 1002, "until": 1004}).json()["total"] == 2
    assert admin.get("/api/audit", params={"q": "AB3"}).json()["total"] == 1
    assert admin.get("/api/audit", params={"action": "sign_in"}).json()["total"] == 0
    assert admin.get("/api/audit", params={"since": "today"}).status_code == 400
    assert admin.get("/api/audit/verify").json() == {"ok": True, "checked": 5, "broken_at": None}
    csv_text = admin.get("/api/audit.csv", params={"reason": "Annual review"}).text
    assert csv_text.splitlines()[0].startswith("id,at,username") and "AB3" in csv_text
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert rows[0]["action_label"] == "Searched plates" and rows[0]["detail"] == ""


def test_audit_chain_detects_tampering(svc):
    log = svc.audit
    for i in range(6):
        log.write("search", "sam", query=f"AB{i}", now=1000.0 + i)
    assert log.verify() == {"ok": True, "checked": 6, "broken_at": None}
    db = svc.store._db
    db.execute("UPDATE audit SET query='ZZ9' WHERE id=3")                  # an edited row
    assert log.verify() == {"ok": False, "checked": 2, "broken_at": 3}
    db.execute("UPDATE audit SET query='AB2' WHERE id=3")
    assert log.verify()["ok"]
    db.execute("DELETE FROM audit WHERE id=4")                             # a removed row
    assert log.verify()["broken_at"] == 5
    db.execute("DELETE FROM audit WHERE id<=2")                            # the oldest rows, not by retention
    assert log.verify()["broken_at"] == 3


def test_audit_pruning_keeps_the_chain_verifiable(svc):
    day = 86400.0
    for i in range(10):
        svc.audit.write("search", "sam", query=f"AB{i}", now=i * day)
    assert svc.audit.prune(days=5, now=10 * day) == 5                      # rows from days 0-4 go
    assert [r["query"] for r in reversed(rows(svc))] == [f"AB{i}" for i in range(5, 10)]
    assert svc.audit.verify() == {"ok": True, "checked": 5, "broken_at": None}
    svc.audit.write("search", "sam", query="new", now=11 * day)
    assert svc.audit.verify()["ok"]
    assert svc.audit.prune(days=1, now=100 * day) == 6                     # everything
    svc.audit.write("search", "sam", query="after", now=101 * day)
    assert svc.audit.verify() == {"ok": True, "checked": 1, "broken_at": None}
    assert rows(svc)[0]["id"] == 12                                         # ids are never reused


def test_janitor_prunes_audit_by_its_own_retention_and_old_sessions(svc):
    day = 86400.0
    svc.audit.write("search", "sam", query="old", now=0.0)
    svc.audit.write("search", "sam", query="recent", now=700 * day)
    u = make_user(svc, "sam", "viewer")
    svc.accounts.start_session(u, now=0.0)
    svc.update_settings({"retention_days": 0, "audit_retention_days": 730})
    svc.janitor_once(now=731 * day)
    assert [r["query"] for r in rows(svc)] == ["recent"] and svc.audit.verify()["ok"]
    assert svc.store._q("SELECT COUNT(*) FROM sessions")[0][0] == 0


def test_debounce_is_per_person_and_ends_after_ten_seconds(svc):
    log = svc.audit
    assert log.write("search", "sam", query="AB", debounce=True, now=100.0)
    assert log.write("search", "sam", query="AB", debounce=True, now=105.0) is None
    assert log.write("search", "kim", query="AB", debounce=True, now=105.0)
    assert log.write("search", "sam", query="AB", debounce=True, now=100.0 + audit.DEBOUNCE_S)
    assert log.write("event_edit", "sam", query="AB", now=111.0) and log.write("event_edit", "sam", query="AB", now=111.0)


def test_browsing_history_is_audited_once_per_page_per_ten_minutes(app, svc, monkeypatch):
    from platescan import audit
    now = [10_000.0]
    monkeypatch.setattr(audit, "clock", lambda: now[0])
    viewer = signed_in(app, "viewer", client=LOCAL, base_url=LOCAL_URL)
    for _ in range(3):                                                     # a polling Overview
        viewer.get("/api/events", params={"limit": 20})
    viewer.get("/api/events", params={"limit": 20, "offset": 20})          # the next page: a new row
    viewer.get("/api/events", params={"limit": 8, "camera_id": 3})        # a camera's recent reads
    viewer.get("/api/events", params={"limit": 8, "camera_id": 3})
    got = list(reversed(rows(svc, "browse")))
    assert [json.loads(r["detail"]) for r in got] == [
        {"offset": 0, "limit": 20, "camera_id": None}, {"offset": 20, "limit": 20, "camera_id": None},
        {"offset": 0, "limit": 8, "camera_id": 3}]
    assert all(r["username"] == "viewer" for r in got)
    now[0] += 599
    viewer.get("/api/events", params={"limit": 20})
    assert len(rows(svc, "browse")) == 3
    now[0] += 2                                                            # 10 minutes on: logged again
    viewer.get("/api/events", params={"limit": 20})
    assert len(rows(svc, "browse")) == 4
    assert admin_label(app) == "Browsed history"


def admin_label(app):
    admin = signed_in(app, "admin", client=LOCAL, base_url=LOCAL_URL)
    return admin.get("/api/audit").json()["actions"]["browse"]


def test_a_password_of_spaces_is_refused_everywhere(svc):
    blank, spaced = " " * 12, " a b c d e f g "  # 15 characters, 7 of them not spaces
    for pw in (blank, spaced, "\t\n" * 8):
        with pytest.raises(ValueError, match="not spaces"):
            svc.accounts.add_user("sam", pw, "viewer")
    svc.accounts.add_user("sam", "correct horse battery", "viewer")         # spaces inside are fine
    with pytest.raises(ValueError, match="not spaces"):
        svc.accounts.create_first_admin("root", blank) if svc.accounts.needs_setup() else svc.accounts.update_user(
            svc.store.get_user(username="sam")["id"], password=blank)
