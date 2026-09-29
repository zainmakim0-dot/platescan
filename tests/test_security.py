import os
import socket
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from platescan import security
from platescan.security import (FORWARDING_HEADERS, Guard, canonical_code, ensure_cert, is_loopback,
                                 lan_addresses, load_secret, new_access_code)
from platescan.server import create_app
from platescan.services import Paths, Services, validate_settings

REMOTE = ("192.168.1.50", 5000)
LOCAL = ("127.0.0.1", 5000)
LOCAL_URL = "http://127.0.0.1:8765"  # the Host a browser on this Mac sends
LAN_IP = "192.168.1.121"             # this Mac's LAN address in these tests
REMOTE_URL = f"http://{LAN_IP}:8765"  # the Host a phone on the LAN sends


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "lan_addresses", lambda: [LAN_IP])
    made = []

    def make(sub="a", code="ABCD2345"):
        s = Services(Paths(tmp_path / sub), photo_reader=None, frame_reader_factory=None, vehicles=None,
                     notifiers=[], start_threads=False)
        if code is not None:
            s.update_settings({"access_code": code})
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


def test_access_code_alphabet():
    c = new_access_code()
    assert len(c) == 8 and not set(c) & set("0O1IL")
    assert len({new_access_code() for _ in range(50)}) == 50


def test_guard_cookie_roundtrip():
    g = Guard(b"k" * 32, lambda: "ABCD2345", https=False)
    v = g.cookie_value(now=1000.0)
    assert g.valid(v, now=1000.0 + 86400) and not g.valid(v, now=1000.0 + 31 * 86400)
    assert not g.valid(v.replace(".", ".x"), now=1000.0) and not g.valid("", now=1000.0)
    assert g.check_code("abcd2345") and not g.check_code("ABCD2346")


def test_guard_rejects_malformed_and_foreign_cookies():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    v = g.cookie_value(now=1000.0)
    expiry, sig = v.split(".", 1)
    for bad in (None, "nodot", f"{expiry}.{sig}é", f"²{expiry}.{sig}", f"{int(expiry) + 1}.{sig}", f".{sig}"):
        assert not g.valid(bad, now=1000.0)  # never raises, never passes
    assert not Guard(b"j" * 32, lambda: "ABCD2345").valid(v, now=1000.0)  # another secret


def test_changing_the_access_code_signs_everyone_out():
    code = {"v": "ABCD2345"}
    g = Guard(b"k" * 32, lambda: code["v"])
    v = g.cookie_value(now=1000.0)
    code["v"] = "WXYZ6789"
    assert not g.valid(v, now=1000.0)
    code["v"] = ""
    assert not g.valid(g.cookie_value(now=1000.0), now=1000.0) and not g.check_code("")


def test_check_code_forgives_dash_space_case_and_rejects_non_ascii():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    assert g.check_code("abcd-2345") and g.check_code(" ABCD 2345 ")
    assert not g.check_code("ÄBCD2345") and not g.check_code("ABCD234")


def test_lan_mode_requires_login_for_remote_clients(svc):
    app = create_app(svc(), lan=True)
    remote = TestClient(app, client=REMOTE, base_url=REMOTE_URL)
    r = remote.get("/api/health", follow_redirects=False)
    assert r.status_code == 401
    assert remote.get("/plates", follow_redirects=False).headers["location"].startswith("/login")
    assert remote.get("/login").status_code == 200
    bad = remote.post("/login", data={"code": "WRONG123"}, follow_redirects=False)
    assert bad.status_code == 200 and "not right" in bad.text
    ok = remote.post("/login", data={"code": "ABCD2345", "next": "/plates"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/plates" and "ps_auth" in ok.cookies
    assert remote.get("/api/health").status_code == 200


def test_login_cookie_flags(svc):
    for https in (False, True):
        remote = TestClient(create_app(svc(f"h{https}"), lan=True, https=https), client=REMOTE, base_url=REMOTE_URL)
        cookie = remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie
        assert ("Secure" in cookie) is https


def test_guarded_responses_by_kind(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    assert remote.get("/media/x.jpg").status_code == 401
    assert remote.post("/api/alerts/ack", json={}).status_code == 401
    assert remote.delete("/api/data").status_code == 401
    assert remote.post("/plates").status_code == 401          # a write is never redirected
    loc = remote.get("/plates/AB12?x=1&y=2", follow_redirects=False).headers["location"]
    assert loc == "/login?next=/plates/AB12%3Fx%3D1%26y%3D2"
    assert remote.get("/login?next=/plates/AB12%3Fx%3D1").text.count('value="/plates/AB12?x=1"') == 1
    assert remote.get("/static/favicon.svg").status_code == 200   # the login page needs it
    assert remote.get("/docs", follow_redirects=False).status_code == 303


def test_login_never_redirects_off_site(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    for nxt in ("//evil.example", "https://evil.example", "/\\evil.example", "/\t/evil.example", "evil", "/login"):
        r = remote.post("/login", data={"code": "ABCD2345", "next": nxt}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/", nxt
    page = remote.get("/login", params={"next": '/"><script>x</script>'}).text
    assert "<script>x" not in page


def test_login_form_post_under_the_csrf_check(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    same = remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                       headers={"Origin": "http://192.168.1.121:8765", "Sec-Fetch-Site": "same-origin"})
    assert same.status_code == 303
    cross = TestClient(create_app(svc("b"), lan=True), client=REMOTE, base_url="http://192.168.1.121:8765")
    r = cross.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                   headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and "ps_auth" not in r.cookies


def test_login_body_is_capped(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    r = remote.post("/login", content=b"code=" + b"A" * 100_000,
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_loopback_is_exempt_and_default_has_no_guard(svc):
    app = create_app(svc(), lan=True)
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/health").status_code == 200
    v6 = TestClient(app, client=("::1", 5000), base_url=LOCAL_URL)  # TestClient can't parse an IPv6 base_url
    assert v6.get("/api/health", headers={"Host": "[::1]:8765"}).status_code == 200
    assert TestClient(app, client=("127.0.0.1", 1), base_url="http://localhost:8765") \
        .get("/api/health").status_code == 200
    default = TestClient(create_app(svc("b")), client=REMOTE, base_url=LOCAL_URL)  # no sign-in without LAN mode
    assert default.get("/api/health").status_code == 200


def test_loopback_exemption_is_not_spoofable(svc):
    app = create_app(svc(), lan=True)
    # the default TestClient peer name is not an address, so it gets no exemption
    assert TestClient(app, base_url=REMOTE_URL).get("/api/health").status_code == 401
    # a forwarding header never grants loopback, and a proxied loopback request loses it
    spoof = TestClient(app, client=REMOTE, base_url=LOCAL_URL, headers={"X-Forwarded-For": "127.0.0.1"})
    assert spoof.get("/api/health").status_code == 401
    for h in ({"X-Forwarded-For": "203.0.113.9"}, {"Forwarded": "for=203.0.113.9"}, {"X-Real-IP": "203.0.113.9"}):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL, headers=h).get("/api/health").status_code == 401
    # DNS rebinding: a page on another name that resolves to 127.0.0.1 is not this Mac's browser tab
    assert TestClient(app, client=LOCAL, base_url="http://evil.example:8765").get("/api/health").status_code == 403


def test_is_loopback():
    assert is_loopback("127.0.0.1") and is_loopback("127.8.9.1") and is_loopback("::1")
    assert is_loopback("::ffff:127.0.0.1")
    for h in ("testclient", "localhost", "192.168.1.50", "", None, "::ffff:192.168.1.5"):
        assert not is_loopback(h)


def test_login_rate_limit(svc):
    remote = TestClient(create_app(svc(), lan=True), client=("192.168.1.77", 5000), base_url=REMOTE_URL)
    codes = [remote.post("/login", data={"code": "NOPE9999"}).status_code for _ in range(11)]
    assert codes[:10] == [200] * 10 and codes[10] == 429
    # even the right code waits, and another address is not affected
    assert remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 429
    other = TestClient(remote.app, client=("192.168.1.78", 5000), base_url=REMOTE_URL)
    assert other.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 303


def test_rate_limit_window_expires():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    assert all(g.allow_attempt("ip", now=100.0 + i) for i in range(10))
    assert not g.allow_attempt("ip", now=200.0)
    assert g.allow_attempt("ip", now=100.0 + 301 + 9)


def test_no_access_code_means_no_remote_login(svc):
    remote = TestClient(create_app(svc(code=None), lan=True), client=REMOTE, base_url=REMOTE_URL)
    assert remote.post("/login", data={"code": ""}, follow_redirects=False).status_code == 200
    assert remote.get("/api/health").status_code == 401


def test_session_secret_is_private_and_stable(svc, tmp_path):
    s = svc()
    create_app(s, lan=True)
    key = s.paths.tls / "session.key"
    assert key.stat().st_mode & 0o777 == 0o600 and len(key.read_bytes()) == 32
    before = key.read_bytes()
    create_app(s, lan=True)
    assert key.read_bytes() == before


def test_lan_endpoint(svc):
    app = create_app(svc(), lan=True, https=True)
    d = TestClient(app, client=("127.0.0.1", 1), base_url="https://127.0.0.1:8830").get("/api/lan").json()
    assert d["lan"] is True and d["https"] is True and d["access_code"] == "ABCD2345"
    assert all(u.startswith("https://") and u.endswith(":8830") for u in d["urls"])
    assert d["qr_svg"] is None or d["qr_svg"].lstrip().startswith("<?xml") or "<svg" in d["qr_svg"]


def test_lan_endpoint_urls_and_qr(svc, monkeypatch):
    monkeypatch.setattr(security, "lan_addresses", lambda: ["192.168.1.121", "10.0.0.4"])
    app = create_app(svc(), lan=True)
    d = TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert d["urls"] == ["http://192.168.1.121:8765", "http://10.0.0.4:8765"]
    assert d["qr_svg"].startswith("<svg") and "#1f3b8f" in d["qr_svg"]
    off = TestClient(create_app(svc("b")), client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert off == {"lan": False, "https": False, "urls": [], "access_code": None, "qr_svg": None}


def test_lan_addresses_are_ipv4_and_not_loopback():
    for a in lan_addresses():
        parts = a.split(".")
        assert len(parts) == 4 and all(p.isdigit() for p in parts) and not a.startswith(("127.", "169.254."))


def _sans(cert):
    return subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-text"], check=True,
                          capture_output=True, text=True).stdout


def test_ensure_cert_covers_hosts_and_is_reused(tmp_path):
    tls = tmp_path / "tls"
    cert, key = ensure_cert(tls, ["192.168.1.121"])
    text = _sans(cert)
    assert "IP Address:192.168.1.121" in text and "DNS:localhost" in text and "IP Address:127.0.0.1" in text
    assert f"DNS:{socket.gethostname().split('.')[0]}.local" in text
    assert "TLS Web Server Authentication" in text
    assert key.stat().st_mode & 0o777 == 0o600 and tls.stat().st_mode & 0o777 == 0o700
    first = cert.read_bytes()
    assert ensure_cert(tls, ["192.168.1.121"])[0].read_bytes() == first  # same hosts: reused
    assert ensure_cert(tls, [])[0].read_bytes() == first                 # fewer hosts: still covered
    ensure_cert(tls, ["10.0.0.4"])
    assert cert.read_bytes() != first and "IP Address:10.0.0.4" in _sans(cert)


def test_ensure_cert_reports_a_missing_openssl(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "OPENSSL", "definitely-not-openssl")
    with pytest.raises(RuntimeError, match="openssl"):
        ensure_cert(tmp_path / "tls", ["192.168.1.121"])


# -- fix round 1 --------------------------------------------------------------------------
def test_default_mode_refuses_dns_rebinding(svc):
    s = svc()
    s.update_settings({"webhook_url": "https://hooks.example/ok"})
    s.store.add_watch("AB*", "keep")
    app = create_app(s)  # no LAN mode: loopback only, no sign-in
    evil = TestClient(app, client=LOCAL, base_url="http://evil.example:8765")
    r = evil.get("/api/events")
    assert r.status_code == 403 and "localhost or 127.0.0.1" in r.json()["detail"]
    assert evil.get("/api/settings").status_code == 403
    assert evil.patch("/api/settings", json={"webhook_url": "https://evil.example/x"},
                      headers={"Origin": "http://evil.example:8765", "Sec-Fetch-Site": "same-origin"}).status_code == 403
    assert evil.delete("/api/data").status_code == 403
    page = evil.get("/", follow_redirects=False)
    assert page.status_code == 403 and page.headers["content-type"].startswith("text/html")
    assert evil.get("/media/x.jpg").status_code == 403 and evil.get("/static/favicon.svg").status_code == 403
    for host in ("127.0.0.1.evil.example", "localhost.evil.example", "192.168.1.121:8765", "evil.example"):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get(
            "/api/health", headers={"Host": host}).status_code == 403, host
    assert s.settings()["webhook_url"] == "https://hooks.example/ok" and len(s.store.list_watch()) == 1
    # a browser tab on this Mac, by any loopback name and port, is served
    for host in ("127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765", "127.0.0.1"):
        assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get(
            "/api/health", headers={"Host": host}).status_code == 200, host


def test_access_code_is_not_a_setting(svc):
    for lan in (False, True):
        s = svc(f"l{lan}")
        c = TestClient(create_app(s, lan=lan), client=LOCAL, base_url=LOCAL_URL)
        g = c.get("/api/settings").json()
        assert "access_code" not in g["settings"] and "retention_days" in g["settings"]
        r = c.patch("/api/settings", json={"access_code": "WXYZ6789", "retention_days": 3})
        assert r.status_code == 400 and "can't be changed here" in r.json()["detail"]
        assert s.settings()["access_code"] == "ABCD2345" and s.settings()["retention_days"] != 3
        ok = c.patch("/api/settings", json={"retention_days": 3}).json()
        assert "access_code" not in ok["settings"]


def test_validate_settings_access_code():
    assert validate_settings({"access_code": "abcd-2345"})["access_code"] == "ABCD2345"
    assert validate_settings({"access_code": " ABCD 2345 "})["access_code"] == "ABCD2345"
    for bad in ("", "ABCD234", "ABCD23456", "ABCD2340", "ABCDO345", "ABCD1345", "ABCDL345", "ABCD!345",
                "ÄBCD2345", "ABCD_2345", 12345678, None):
        with pytest.raises(ValueError):
            validate_settings({"access_code": bad})
    assert canonical_code(new_access_code()) is not None


def test_rate_limit_is_also_global():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    assert all(g.allow_attempt(f"10.0.{i // 250}.{i % 250}", now=1000.0) for i in range(100))
    assert not g.allow_attempt("10.9.9.9", now=1000.0)          # a new address, but 100 tries already
    assert g.allow_attempt("10.9.9.9", now=1000.0 + 301)         # the window moves on


def test_rate_limit_groups_ipv6_by_64():
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    for i in range(10):
        assert g.allow_attempt(f"2001:db8:0:1::{i + 1:x}", now=1000.0)  # ten addresses, one /64
    assert not g.allow_attempt("2001:db8:0:1:ffff::1", now=1000.0)
    assert g.allow_attempt("2001:db8:0:2::1", now=1000.0)              # the next /64 is its own
    for _ in range(9):
        assert g.allow_attempt("192.0.2.7", now=1000.0)
    assert g.allow_attempt("::ffff:192.0.2.7", now=1000.0)             # the IPv4-mapped form: the 10th try...
    assert not g.allow_attempt("192.0.2.7", now=1000.0)                # ...in the same bucket


def test_rate_limit_table_is_capped_and_sweeps_are_rare(monkeypatch):
    g = Guard(b"k" * 32, lambda: "ABCD2345")
    g.global_attempts = 10 ** 9  # isolate the address cap
    sweeps = []
    real = g._sweep
    monkeypatch.setattr(g, "_sweep", lambda now: (sweeps.append(now), real(now)))
    t0, now = time.perf_counter(), 1000.0
    results = []
    for i in range(5000):
        now += 0.001
        results.append(g.allow_attempt(f"10.{i // 65536}.{i // 256 % 256}.{i % 256}", now=now))
    elapsed = time.perf_counter() - t0
    assert results[:4096] == [True] * 4096 and not any(results[4096:])   # new addresses wait once full
    assert len(g._attempts) == 4096 and len(sweeps) <= 3 and elapsed < 1.0, (len(sweeps), elapsed)
    later = now + 301
    assert g.allow_attempt("10.200.0.1", now=later)                       # quiet addresses were swept
    assert len(g._attempts) == 1


def test_login_answers_429_at_the_global_cap(svc):
    app = create_app(svc(), lan=True)
    for i in range(10):
        c = TestClient(app, client=(f"192.168.2.{i}", 5000), base_url=REMOTE_URL)
        assert [c.post("/login", data={"code": "NOPE9999"}).status_code for _ in range(10)] == [200] * 10
    fresh = TestClient(app, client=("192.168.3.1", 5000), base_url=REMOTE_URL)
    assert fresh.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 429
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/health").status_code == 200


def test_load_secret_tightens_permissions_every_time(tmp_path):
    key = tmp_path / "tls" / "session.key"
    first = load_secret(key)
    os.chmod(key, 0o644)
    os.chmod(key.parent, 0o755)
    assert load_secret(key) == first
    assert key.stat().st_mode & 0o777 == 0o600 and key.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("header", FORWARDING_HEADERS)
def test_every_forwarding_header_removes_the_loopback_exemption(svc, header):
    assert {"forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "via", "cf-connecting-ip",
            "true-client-ip"} <= set(FORWARDING_HEADERS)
    app = create_app(svc(), lan=True)
    c = TestClient(app, client=LOCAL, base_url=LOCAL_URL)
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/health", headers={header: "203.0.113.9"}).status_code == 401


class _Reader:
    def load(self):
        pass


def _run_main(monkeypatch, tmp_path, *argv):
    """server.main() with a test Services and server.serve captured instead of serving."""
    import platescan.server as server_mod
    import platescan.services as services_mod
    s = Services(Paths(tmp_path), photo_reader=_Reader(), frame_reader_factory=None, vehicles=None,
                 notifiers=[], start_threads=False)
    ran = {}
    monkeypatch.setattr(services_mod, "default_services", lambda paths=None: s)
    monkeypatch.setattr(server_mod, "serve", lambda app, **kw: ran.update(app=app, **kw))
    monkeypatch.setattr(sys, "argv", ["platescan-web", *argv])
    from platescan.server import main
    main()
    s.stop()
    return s, ran


def test_main_lan_https_and_new_code(monkeypatch, tmp_path, capsys):
    s, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--https", "--port", "8831")
    code = s.settings()["access_code"]
    out = capsys.readouterr().out
    assert canonical_code(code) == code and f"Access code: {code[:4]}-{code[4:]}" in out
    assert ran["app"].state.lan is True and ran["app"].state.https is True and ran["proxy_headers"] is False
    assert ran["ssl_certfile"].endswith("cert.pem") and ran["ssl_keyfile"].endswith("key.pem")
    s2, _ = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0")
    assert s2.settings()["access_code"] == code                          # kept across restarts
    s3, ran3 = _run_main(monkeypatch, tmp_path, "--new-code")
    new = s3.settings()["access_code"]
    assert new != code and canonical_code(new) == new and f"New access code: {new[:4]}-{new[4:]}" in capsys.readouterr().out
    assert ran3["app"].state.lan is False and "ssl_certfile" not in ran3


# -- server batch: LAN Host allowlist ------------------------------------------------------

def test_lan_mode_answers_only_at_its_own_names(svc, monkeypatch):
    monkeypatch.setattr(security.socket, "gethostname", lambda: "Studio-Mac.home.arpa")
    app = create_app(svc(), lan=True, allow_hosts=["platescan.example", "fd00::5"])
    remote = TestClient(app, client=REMOTE, base_url=REMOTE_URL)
    for host in (f"{LAN_IP}:8765", LAN_IP, "studio-mac.local:8765", "STUDIO-MAC.LOCAL", "localhost:8765",
                 "127.0.0.1:8765", "[::1]:8765", "platescan.example:8765", "[fd00::5]:8765"):
        assert remote.get("/api/health", headers={"Host": host}).status_code == 401, host   # past the Host check
    for host in ("evil.example", "evil.example:8765", "192.168.1.122:8765", "studio-mac.local.evil.example",
                 "studio-mac", "studio-mac.home.arpa", f"{LAN_IP}.nip.io", "10.0.0.4"):
        r = remote.get("/api/health", headers={"Host": host})
        assert r.status_code == 403 and "--allow-host" in r.json()["detail"], host
    page = remote.get("/", headers={"Host": "evil.example"}, follow_redirects=False)
    assert page.status_code == 403 and page.headers["content-type"].startswith("text/html")
    assert remote.get("/login", headers={"Host": "evil.example"}).status_code == 403
    # a browser tab on this Mac is still trusted at a loopback name, and only there
    assert TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/health").status_code == 200
    assert TestClient(app, client=LOCAL, base_url="http://studio-mac.local:8765").get("/api/health").status_code == 401


def test_rebinding_page_cannot_spend_the_sign_in_limit(svc):
    app = create_app(svc(), lan=True)
    for i in range(12):                              # more than enough tries to hit the global cap of 100...
        evil = TestClient(app, client=(f"192.168.4.{i}", 5000), base_url="http://evil.example:8765")
        assert {evil.post("/login", data={"code": "NOPE9999"}).status_code for _ in range(10)} == {403}
    phone = TestClient(app, client=REMOTE, base_url=REMOTE_URL)     # ...but none of them counted
    assert phone.post("/login", data={"code": "ABCD2345"}, follow_redirects=False).status_code == 303


def test_host_parser_is_strict():
    from platescan.security import host_name
    good = {"localhost": "localhost", "LOCALHOST:8765": "localhost", "127.0.0.1": "127.0.0.1",
            "192.168.1.121:65535": "192.168.1.121", "[::1]:8765": "::1", "[0:0::1]": "::1",
            "studio-mac.local": "studio-mac.local", "a.b-c.d": "a.b-c.d"}
    for value, name in good.items():
        assert host_name(value) == name, value
    for bad in ("", None, "user@localhost", "user:pw@localhost:8765", "localhost/x", "localhost?x", "localhost#x",
                "localhost, evil.example", "localhost,evil.example", "localhost:", "localhost:abc", "localhost:99999",
                "localhost:8765:1", "::1", "[::1", "[::1]x", "[zz::1]", "[fe80::1%25en0]", " localhost", "localhost ",
                "local host", "localhost\n", "-bad.example", "bad-.example", "a..b", "localhost.", "*.local",
                "loc\x00alhost", "under_score.local", "127.0.0.1\\@evil.example"):
        assert host_name(bad) is None, repr(bad)


@pytest.mark.parametrize("lan", [False, True])
def test_a_repeated_or_malformed_host_is_refused(svc, lan):
    import asyncio

    app = create_app(svc(f"d{lan}"), lan=lan)
    mw = app.build_middleware_stack()                 # the outermost layer is the Host check

    def status(headers):
        scope = {"type": "http", "method": "GET", "path": "/api/health", "raw_path": b"/api/health",
                 "query_string": b"", "headers": headers, "client": LOCAL, "server": ("127.0.0.1", 8765),
                 "scheme": "http", "http_version": "1.1", "root_path": "", "app": app}
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            sent.append(msg)

        asyncio.run(mw(scope, receive, send))
        return next(m["status"] for m in sent if m["type"] == "http.response.start")

    assert status([(b"host", b"127.0.0.1:8765")]) == 200
    assert status([(b"host", b"127.0.0.1:8765"), (b"host", b"evil.example")]) == 403
    assert status([(b"host", b"127.0.0.1:8765"), (b"host", b"127.0.0.1:8765")]) == 403
    assert status([]) == 403
    assert status([(b"host", b"user@127.0.0.1:8765")]) == 403
    assert status([(b"host", b"127.0.0.1:8765/x")]) == 403


def test_allow_host_needs_lan_mode(svc, monkeypatch, tmp_path, capsys):
    # without LAN mode nobody signs in, so an extra name (a tunnel, a proxy) would be wide open
    with pytest.raises(ValueError, match="needs --host 0.0.0.0"):
        create_app(svc(), allow_hosts=["platescan.test"])
    for argv in (["--allow-host", "platescan.test"], ["--host", "127.0.0.1", "--allow-host", "tunnel.example"],
                 ["--host", "localhost", "--allow-host", "x.example"]):
        with pytest.raises(SystemExit) as e:
            _run_main(monkeypatch, tmp_path, *argv)
        assert e.value.code == 2, argv
        assert ("--allow-host needs --host 0.0.0.0 (names outside this Mac must sign in with the access code)"
                in capsys.readouterr().err), argv
    app = create_app(svc("b"))                          # and default mode answers at loopback names only
    assert TestClient(app, client=LOCAL, base_url="http://platescan.test:8765").get("/api/health").status_code == 403


def test_lan_names_are_looked_up_with_the_app_again_on_api_lan_and_rarely_otherwise(svc, monkeypatch):
    looks, addresses = [], ["10.0.0.9"]
    monkeypatch.setattr(security, "lan_addresses", lambda: looks.append(1) or list(addresses))
    now = [1000.0]
    monkeypatch.setattr(security, "clock", lambda: now[0])
    app = create_app(svc(), lan=True)
    assert looks == [1]                                 # built with the app, before any request
    c = TestClient(app, client=REMOTE, base_url="http://10.0.0.9:8765")
    assert c.get("/api/health").status_code == 401 and looks == [1]
    addresses[:] = ["10.0.0.7"]                         # the Mac joins another network
    now[0] += 5
    assert c.get("/api/health", headers={"Host": "10.0.0.7:8765"}).status_code == 403   # looked < 30 s ago
    assert looks == [1]
    now[0] += security.HOSTS_REFRESH_S
    assert c.get("/api/health", headers={"Host": "10.0.0.7:8765"}).status_code == 401   # a new look finds it
    assert len(looks) == 2 and c.get("/api/health", headers={"Host": "evil.example"}).status_code == 403
    assert len(looks) == 2                              # no new look within the window
    addresses[:] = ["10.0.0.5"]
    now[0] += 1
    lan = TestClient(app, client=LOCAL, base_url=LOCAL_URL).get("/api/lan").json()
    assert lan["urls"] == ["http://10.0.0.5:8765"] and len(looks) == 3     # one look serves both
    assert c.get("/api/health", headers={"Host": "10.0.0.5:8765"}).status_code == 401   # the shown address works
    assert c.get("/api/health", headers={"Host": "10.0.0.7:8765"}).status_code == 403   # the old one doesn't
    assert len(looks) == 3


def test_main_allow_host(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(security, "lan_addresses", lambda: [LAN_IP])
    s, ran = _run_main(monkeypatch, tmp_path, "--host", "0.0.0.0", "--allow-host", "Platescan.Example",
                       "--allow-host", "cam.lan:8765")
    app = ran["app"]
    for base in ("http://platescan.example:8765", "http://cam.lan:8765", REMOTE_URL):
        assert TestClient(app, client=REMOTE, base_url=base).get("/api/health").status_code == 401, base
    assert TestClient(app, client=REMOTE, base_url="http://other.example").get("/api/health").status_code == 403
    s2, ran2 = _run_main(monkeypatch, tmp_path, "--host", "100.64.1.2")   # a specific address is answered at
    assert TestClient(ran2["app"], client=REMOTE, base_url="http://100.64.1.2:8765").get(
        "/api/health").status_code == 401
    with pytest.raises(SystemExit):
        _run_main(monkeypatch, tmp_path, "--allow-host", "evil.example/x")
    assert "not a host name" in capsys.readouterr().err


# -- final review ---------------------------------------------------------------------------

def _no_framing(r) -> bool:
    return (r.headers.get_list("x-frame-options") == ["DENY"]
            and "frame-ancestors 'none'" in r.headers.get("content-security-policy", ""))


def test_every_response_refuses_to_be_framed(svc):
    """Clickjacking: pages, the API, refusals and the sign-in page all say "never in a frame"."""
    local = TestClient(create_app(svc("a")), base_url=LOCAL_URL)
    for r in (local.get("/"), local.get("/api/health"), local.get("/static/app.css"),
              local.get("/api/events/999"),                                     # a 404
              local.get("/api/health", headers={"Host": "evil.example"}),       # the Host refusal
              local.post("/api/watchlist", json={"pattern": "A*"}, headers={"Origin": "http://evil.example"})):
        assert _no_framing(r), (r.request.url, r.status_code, r.headers)
    lan = create_app(svc("b"), lan=True)
    phone = TestClient(lan, client=REMOTE, base_url=REMOTE_URL)
    for r in (phone.get("/api/health"),                                         # 401 before sign-in
              phone.get("/login"),                                              # sets its own XFO: not doubled
              phone.get("/settings", follow_redirects=False)):
        assert _no_framing(r), (r.request.url, r.status_code, r.headers)


def test_the_web_app_logs_no_api_key_or_webhook_token(caplog):
    """httpx logs every request's full URL at INFO: the CarsXE key is in the query string and a
    webhook URL often holds a token. The web app's logging keeps both out of its output."""
    import logging

    import httpx

    from platescan.alerts import WebhookNotifier
    from platescan.server import QUIET_LOGGERS, configure_logging
    from platescan.vehicle import CarsXELookup

    key, token = "CARSXE-KEY-5b1f", "hook-token-9c2e"
    hook = f"https://hooks.example/services/{token}?token={token}"

    def answer(request):
        if "carsxe" in request.url.host:
            return httpx.Response(200, json={"success": True, "make": "Honda", "vin": "V1"})
        if request.url.host == "down.example":
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        return httpx.Response(200)

    def lookups_and_hooks():
        client = httpx.Client(transport=httpx.MockTransport(answer))
        assert CarsXELookup(key, client=client).lookup("AXJL595").make == "Honda"
        assert WebhookNotifier(lambda: {"webhook_url": hook}, client).send_sync("t", "b", {}) == (True, "HTTP 200")
        down = hook.replace("hooks.example", "down.example")
        ok, detail = WebhookNotifier(lambda: {"webhook_url": down}, client).send_sync("t", "b", {})
        assert not ok and token not in detail                                  # shown in Settings, and logged
        logging.getLogger("platescan").warning("webhook failed: %s", detail)

    levels = {name: logging.getLogger(name).level for name in QUIET_LOGGERS}
    try:
        for name in QUIET_LOGGERS:                                              # as before the fix...
            logging.getLogger(name).setLevel(logging.NOTSET)
        with caplog.at_level(logging.DEBUG):
            lookups_and_hooks()
        assert key in caplog.text and token in caplog.text                     # ...both leaked
        caplog.clear()
        configure_logging()
        with caplog.at_level(logging.DEBUG):
            lookups_and_hooks()
        assert caplog.records and key not in caplog.text and token not in caplog.text, caplog.text
    finally:
        for name, level in levels.items():
            logging.getLogger(name).setLevel(level)


def test_carsxe_refusal_message_never_repeats_the_key():
    import httpx

    from platescan.vehicle import CarsXELookup

    key = "CARSXE-KEY-5b1f"
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(401, json={"message": f"Invalid key {key}"})))
    with pytest.raises(PermissionError) as e:
        CarsXELookup(key, client=client).lookup("AXJL595")
    assert key not in str(e.value) and str(e.value).startswith("CarsXE: Invalid key")


def test_camera_flag_stores_a_local_file_as_an_absolute_path(monkeypatch, tmp_path):
    work = tmp_path / "work"
    (work / "clips").mkdir(parents=True)
    monkeypatch.chdir(work)
    s, _ = _run_main(monkeypatch, tmp_path, "--camera", "clips/lot.mp4", "--loop")
    [cam] = s.store.list_cameras()
    assert cam["source"] == str(work / "clips" / "lot.mp4") and cam["name"] == "lot.mp4" and cam["loop"]
    s.store.update_camera(cam["id"], source="clips/lot.mp4")                    # stored as typed by an older start
    s, _ = _run_main(monkeypatch, tmp_path, "--camera", "clips/lot.mp4")
    assert [c["source"] for c in s.store.list_cameras()] == [str(work / "clips" / "lot.mp4")]  # fixed, not doubled
    for raw in ("0", "rtsp://gate.local/stream", "http://cam.local/video.mjpg"):
        s, _ = _run_main(monkeypatch, tmp_path, "--camera", raw)
        assert any(c["source"] == raw for c in s.store.list_cameras()), raw     # kept as given


def _contrast_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parent.parent / "scripts" / "check_contrast.py"
    spec = importlib.util.spec_from_file_location("check_contrast", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _login_themes():
    import re
    blocks = re.findall(r":root\{([^{}]*)\}", security.LOGIN_CSS)
    assert len(blocks) == 2, "LOGIN_CSS has a night :root block and a daylight one"
    cc = _contrast_script()
    night = cc.tokens(cc.declarations(blocks[0]))
    return cc, night, {**night, **cc.tokens(cc.declarations(blocks[1]))}


def test_login_page_uses_the_apps_night_drive_colours():
    # The sign-in page cannot load app.css's tokens (it is self-contained), so it repeats them:
    # every colour it sets is app.css's own value in the same theme, so check_contrast.py's
    # ratios hold for it, and it drifts with the app only through this test.
    cc, night, day = _login_themes()
    css = cc.CSS.read_text()
    app_night = cc.tokens(cc.rules(css, ":root"))
    app_day = {**app_night, **cc.tokens(cc.rules(css, ':root[data-theme="light"]'))}
    same = lambda a, b: a.replace(" ", "").lower() == b.replace(" ", "").lower()  # noqa: E731
    for mine, app, theme in ((night, app_night, "night"), (day, app_day, "daylight")):
        for name, value in mine.items():
            assert name in app, f"--{name} is not an app token"
            assert same(value, app[name]), f"{theme} --{name}: {value} is not app.css's {app[name]}"


def test_login_page_text_contrast():
    cc, night, day = _login_themes()
    app = cc.themes()
    for theme, props in (("night", night), ("daylight", day)):
        env = cc.Env(props)
        # The text sits on the card: glass over the page base under each glow (the card's amber
        # corner lies under the button only).
        card = {n: s for n, s in app[theme]["worst"].items() if n.startswith("glass panel")}
        assert len(card) == 4
        err_bg = env.color("color-mix(in srgb,var(--stop) 16%,transparent)")
        pairs = [
            ("ink", env.opaque("var(--ink)"), card),
            ("fog (the hint)", env.opaque("var(--fog)"), card),
            ("the error", env.opaque("color-mix(in srgb,var(--stop) 70%,var(--ink))"),
             {n: cc.over(err_bg, s) for n, s in card.items()}),
            ("the code on the plate", env.opaque("var(--plate-ink)"), {"plate": env.opaque("var(--plate)")}),
            ("the placeholder on the plate", env.opaque("color-mix(in srgb,var(--plate-ink) 75%,var(--plate))"),
             {"plate": env.opaque("var(--plate)")}),
            ("the button label", env.opaque("var(--amber-ink)"), {"amber": env.opaque("var(--amber-fill)")}),
        ]
        for label, fg, surfaces in pairs:
            where, r = min(((n, cc.ratio(fg, s)) for n, s in surfaces.items()), key=lambda x: x[1])
            assert r >= 4.5, f"{theme} {label}: {r:.2f} on {where}"
        ring = env.opaque("var(--amber)")
        assert min(cc.ratio(ring, s) for s in card.values()) >= 3.0, f"{theme} focus ring"
    assert "color-mix(in srgb,var(--plate-ink) 75%,var(--plate))" in security.LOGIN_CSS  # the placeholder checked above
    assert "prefers-reduced-motion:reduce" in security.LOGIN_CSS


def test_login_page_is_self_contained_and_signs_in_from_a_browser(svc):
    remote = TestClient(create_app(svc(), lan=True), client=REMOTE, base_url=REMOTE_URL)
    page = remote.get("/login").text
    # nothing but inline CSS and the vendored fonts and icon, which are open before sign-in
    assert "<script" not in page and "http://" not in page.split("</style>")[1] and "https://" not in page
    for ref in ("/static/fonts/barlow-400.woff2", "/static/fonts/barlow-500.woff2",
                "/static/fonts/barlow-condensed-700.woff2", "/static/favicon.svg"):
        assert ref in page and remote.get(ref).status_code == 200, ref
    # no-referrer would make the browser send the form's POST with Origin: null, which the CSRF
    # check refuses: nobody could sign in. same-origin sends no referrer to other sites either.
    assert '<meta name="referrer" content="same-origin">' in page
    assert remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                       headers={"Origin": "null"}).status_code == 403  # why no-referrer broke sign-in
    ok = remote.post("/login", data={"code": "ABCD2345"}, follow_redirects=False,
                     headers={"Origin": REMOTE_URL, "Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 303 and "ps_auth" in ok.cookies
